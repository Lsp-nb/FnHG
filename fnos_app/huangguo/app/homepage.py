"""Read public catalogue markup as data. Never serve the site's scripts or HTML."""
import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit


_CARDS = {'hg-drama-card': 'video', 'hg-topic-card': 'topic', 'hg-post-card': 'image',
          'hg-rank-item': 'video', 'hg-cate-feed__card': 'image',
          'hg-search-suggest__hot-item': 'video'}
_VOID = set('area base br col embed hr img input link meta param source track wbr'.split())
_SKIP = {'script', 'style', 'template', 'noscript', 'footer', 'iframe', 'svg'}
_HERO = re.compile(r'(?:^|[-_ ])(?:hero|banner|carousel|spotlight)(?:[-_ ]|$)')
_KEYS = {'video': r'/(?:video|detail)/([0-9]{1,12})/?', 'image': r'/archives/([0-9]{1,12})/?',
         'topic': r'/topics/([^/]{1,128})/?'}
_EPISODE = re.compile(r'(更新至(?:\s*第)?|全|共)?\s*(\d{1,5})\s*集')
_FIELDS = {'hg-drama-card__views': 'heat_label', 'hg-rank-item__heat-value': 'heat_label',
           'hg-search-suggest__heat': 'heat_label', 'hg-search-suggest__hot-title': 'title',
           'hg-drama-card__episode': 'episode_label', 'hg-rank-item__ep': 'episode_label',
           'hg-drama-card__badge': 'badge', 'hg-cate-feed__intro': 'desc',
           'hg-cate-feed__date': 'created_at', 'hg-cate-feed__category': 'category',
           'hg-topic-card__desc': 'desc', 'hg-rank-item__desc': 'desc'}


def route(title):
    for words, target in [('原创', 'original'), ('漫剧', 'manju'), ('吃瓜|黑料', 'chigua'),
                          ('专题', 'topics'), ('最新|上新|最近更新', 'latest'), ('热播|热门|人气', 'hot'),
                          ('潜力', 'potential'), ('推荐榜|精选推荐', 'recommend'), ('短剧', 'duanju')]:
        if re.search(words, title):
            return target
    return ''


def _text(value, limit=160):
    return ' '.join(value.split())[:limit] if isinstance(value, str) else ''


def _url(base, src):
    if not isinstance(src, str) or not src or len(src) > 2048:
        return ''
    try:
        url = urljoin(base + '/', src)
        parts = urlsplit(url)
        if parts.scheme in ('http', 'https') and parts.hostname and not parts.username:
            return url
    except ValueError:
        pass
    return ''


def _stats(score, episode):
    rating = re.search(r'\d{1,2}(?:\.\d{1,2})?', str(score))
    ep = _EPISODE.search(episode)
    return dict(score=float(rating[0]) if rating else 0, ep_count=int(ep[2]) if ep else 0,
                episode_label=ep[0].strip() if ep else '')


def _slides(raw, base):
    """Only consume the two bounded JSON arrays embedded in the home carousel."""
    if len(raw) > 512 * 1024:
        return []
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return []
    result, seen = [], set()
    for slide in data if isinstance(data, list) else []:
        if not isinstance(slide, dict) or slide.get('isAd'):
            continue
        key = str(slide.get('videoId', ''))
        if not re.fullmatch(r'[1-9][0-9]{0,11}', key) or key in seen:
            continue
        seen.add(key)
        tags = slide.get('tags')
        tags = [_text(t, 24) for t in tags[:8] if _text(t)] if isinstance(tags, list) else []
        banner = _url(base, slide.get('cover'))
        mobile = _url(base, slide.get('mobileCover'))
        cover = _url(base, slide.get('thumb')) or banner or mobile
        result.append(dict(id=int(key), type='video', title=_text(slide.get('title')), tags=tags,
                           cover=cover, banner=banner or mobile or cover, mobile_banner=mobile or banner or cover,
                           subtitle=_text(slide.get('mobileSubtitle')), desc=_text(slide.get('desc'), 500),
                           heat_label=_text(slide.get('views'), 24),
                           **_stats(slide.get('score'), _text(slide.get('episode')))))
        if len(result) == 20:
            break
    return result


class HomeParser(HTMLParser):
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.stack = []
        self.sections = []
        self.featured = []
        self.slides = {}
        self.notices = []
        self.suggestions = {'hot': [], 'guess': []}
        self.tags = []
        self.tag_slugs = {}
        self.heading = ''
        self.group = None
        self.card = None
        self.skip = None
        self.capture = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        cls = attrs.get('class') or ''
        classes = cls.split()
        if tag not in _VOID:
            self.stack.append((tag, bool(_HERO.search(cls)), 'hg-search-suggest' in classes))
        depth = len(self.stack)
        if self.skip is not None:
            return
        if tag == 'script' and attrs.get('type') == 'application/json':
            for name in ('data-hero-slides', 'data-hero-mobile-slides'):
                if name in attrs:
                    self.capture = (depth, name, [])
                    return
        if tag in _SKIP or ('hidden' in attrs and 'hg-search-suggest' not in classes):
            if tag not in _VOID:
                self.skip = depth
            return
        if tag == 'br':
            return
        path = ''
        if tag == 'a':
            try:
                path = urlsplit(attrs.get('href') or '').path
            except ValueError:
                pass
        if self.card is None and tag not in _VOID:
            kind = next((_CARDS[c] for c in classes if c in _CARDS), '')
            banner = any(frame[1] for frame in self.stack) or (
                not kind and not self.sections and any(c in classes for c in ('swiper-slide', 'hg-slide')))
            if kind or (banner and tag == 'a'):
                suggestion = ''
                if any(frame[2] for frame in self.stack):
                    suggestion = 'hot' if 'hg-search-suggest__hot-item' in classes else 'guess'
                visibility = next((v for v in ('desktop', 'mobile') if f'hg-home-featured-{v}-only' in classes), '')
                self.card = dict(depth=depth, kind=kind or 'video', banner=banner, suggestion=suggestion,
                                 visibility=visibility, text=[], title='', tags=[], badges=[], cover='', key=None)
            elif 'hg-announce__text' in classes:
                self.capture = (depth, 'notice', [])
            elif 'hg-announce__link' in classes and self.notices:
                link = _url(self.base, attrs.get('href'))
                if link.startswith('https://'):
                    self.notices[-1]['url'] = link
                    self.capture = (depth, 'notice_link', [])
            elif tag in ('h1', 'h2', 'h3') or re.search(r'(?:section|block|shelf|module|floor|channel|group|head)[-_]+title\b', cls):
                self.capture = (depth, 'heading', [])
            elif tag == 'a' and ('hg-tag' in classes or '/tag/' in path):
                self.capture = (depth, 'tag', [])
                match = re.fullmatch(r'/tag/([a-zA-Z0-9_-]{1,128})/?', path)
                self.tag_slug = match[1] if match else ''
        card = self.card
        if not card:
            return
        if tag == 'a':
            match = re.fullmatch(_KEYS[card['kind']], path)
            if match and not card['key']:
                card['key'] = match[1] if card['kind'] == 'topic' else int(match[1])
        if tag == 'img' or attrs.get('data-src'):
            src = attrs.get('data-src') or attrs.get('data-original') or attrs.get('src') or ''
            if not card['cover'] and 'cover-placeholder' not in src and '/static/web/images/' not in src:
                card['cover'] = _url(self.base, src)
        if not card['title']:
            card['title'] = attrs.get('title') or attrs.get('alt') or attrs.get('aria-label') or ''
        if tag not in _VOID:
            field = next((_FIELDS[c] for c in classes if c in _FIELDS), '')
            if 'hg-tag' in classes or '/tag/' in path:
                field = 'tag'
            elif '__title' in cls or tag in ('h2', 'h3', 'h4'):
                field = 'title'
            elif '__score' in cls:
                field = 'score'
            if field:
                self.capture = (depth, field, [])

    def handle_data(self, data):
        if self.skip is not None:
            return
        if self.capture:
            self.capture[2].append(data)
        if self.card:
            self.card['text'].append(data)

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        for i in range(len(self.stack)-1, -1, -1):
            if self.stack[i][0] == tag:
                break
        else:
            return
        del self.stack[i:]
        if self.skip is not None:
            if self.skip <= i:
                return
            self.skip = None
        if self.capture and self.capture[0] > i:
            _, field, pieces = self.capture
            self.capture = None
            self.finish_field(field, ''.join(pieces))
        if self.card and self.card['depth'] > i:
            self.finish_card(self.card)
            self.card = None

    def finish_field(self, field, raw):
        if field.startswith('data-hero-'):
            self.slides[field] = _slides(raw, self.base)
            return
        value = _text(raw, 500)
        if not value:
            return
        if field == 'heading':
            self.heading = re.sub(r'\s*(?:查看更多|更多|换一换).*$', '', value)[:40]
            self.group = None
        elif field == 'notice' and len(self.notices) < 10:
            self.notices.append({'text': value})
        elif field == 'notice_link':
            self.notices[-1]['label'] = value[:32]
        elif field == 'tag' and len(value) <= 24:
            tags = self.card['tags'] if self.card else self.tags
            if value not in tags and len(tags) < 40:
                tags.append(value)
                if not self.card and self.tag_slug:
                    self.tag_slugs[value] = self.tag_slug
        elif self.card and field == 'badge':
            self.card['badges'].append(value)
        elif self.card:
            self.card[field] = value

    def finish_card(self, card):
        key, kind = card['key'], card['kind']
        if not key:
            return
        body = ' '.join(' '.join(card['text']).split())
        title = (card['title'].strip() or body or str(key))[:160]
        item = dict(title=title, cover=card['cover'], tags=card['tags'], type=kind)
        for field in ('desc', 'heat_label', 'created_at', 'category', 'visibility'):
            if card.get(field):
                item[field] = card[field]
        if kind == 'topic':
            count = re.search(r'(\d{1,6})\s*部', body)
            item.update(slug=key, count=int(count[1]) if count else 0)
        else:
            item['id'] = key
        if kind == 'video':
            item.update(_stats(card.get('score', ''), card.get('episode_label') or body))
            for flag, label in [('original', '原创'), ('new', '新片'), ('hot', '热播')]:
                item['is_' + flag] = label in card['badges']
            if card['suggestion']:
                target = self.suggestions[card['suggestion']]
                if len(target) < 12:
                    target.append(item)
                return
            if card['banner']:
                if len(self.featured) < 20 and all(v['id'] != key for v in self.featured):
                    self.featured.append(item)
                return
        if not self.group or self.group['kind'] != kind:
            if len(self.sections) >= 24:
                return
            label = self.heading or {'video':'首页推荐', 'topic':'专题', 'image':'吃瓜'}[kind]
            self.group = dict(title=label, kind=kind, target=route(label), items=[])
            self.sections.append(self.group)
        items = self.group['items']
        if len(items) < 100 and all(x.get('id', x.get('slug')) != key or
                                    x.get('visibility') != item.get('visibility') for x in items):
            items.append(item)


def parse_home(html, base):
    page = HomeParser(base)
    page.feed(html)
    page.close()
    mobile = page.slides.get('data-hero-mobile-slides', [])
    featured = page.slides.get('data-hero-slides') or mobile or page.featured
    return dict(source='site', featured=featured, mobile_featured=mobile,
                tags=page.tags, tag_slugs=page.tag_slugs, sections=page.sections,
                notice='　'.join(x['text'] for x in page.notices), notices=page.notices,
                suggestions=page.suggestions)


def parse_catalog(html, base, kind='video', panel=''):
    """Read just the list for this tab, excluding related works and other tabs."""
    main = re.search(r'<main\b[^>]*>(.*?)</main>', html, re.S)
    body = main[1] if main else html
    if panel:
        # On the first channel page the latest list is rendered inside a lazy template.
        start = re.search(r'<div\b[^>]*class="hg-card-grid\b[^"]*"[^>]*data-channel-panel="' +
                          re.escape(panel) + r'"[^>]*>', body)
        if start:
            body = body[start.end():]
            body = re.split(r'<div\b[^>]*class="hg-card-grid\b[^"]*"[^>]*data-channel-panel=', body, maxsplit=1)[0]
            template = re.search(r'<template\b[^>]*data-panel-cards="' + re.escape(panel) +
                                 r'"[^>]*>(.*?)</template>', body, re.S)
            if template:
                body = template[1] + body[template.end():]
    pages = re.search(r'<[^>]*data-hg-pager-jump[^>]*data-pages="(\d{1,6})"', body)
    cards = re.split(r'<(?:div|section|nav)\b[^>]*class="hg-(?:pager|topic-related|faq)\b', body, maxsplit=1)[0]
    parser = HomeParser(base)
    parser.feed(cards)
    parser.close()
    items = next((s['items'] for s in parser.sections if s['kind'] == kind), [])
    return items, {'pages': int(pages[1]) if pages else 1}
