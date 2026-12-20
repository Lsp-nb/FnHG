import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'huangguo/app'))
from hg_site import DEFAULT_BASE, SiteClient, HGCoreError
from homepage import parse_catalog, parse_home
sys.path.pop(0)


BASE = 'https://demo.example.com'


def card(n):
    return (f'<article class="hg-drama-card"><a href="/video/{n}/">'
            f'<img data-src="/covers/{n}.jpg" alt="封面"><h3 class="hg-drama-card__title">剧集 {n}</h3></a>'
            '<span class="hg-drama-card__score">★ 9.2</span><span>更新至第 12 集</span>'
            '<a href="/tag/1/" class="hg-tag">旅行</a></article>')


class HomeTests(unittest.TestCase):
    def setUp(self):
        self.client = SiteClient.__new__(SiteClient)
        self.client.base = BASE
        self.client.settings = Mock(data={"base": BASE})
        self.client._http = Mock()
        self.client._api_get = Mock()
        self.client.log = Mock()

    def test_pinned_dom_order_and_deduplication_per_shelf(self):
        page = ('<div class="hg-hero"><a href="/video/4/"><img alt="精选" src="/poster.png"></a></div>'
                '<a class="hg-tag" href="/tag/2/">城市</a><h2>最新更新 <a>更多</a></h2>'
                + card(4) + card(9) + card(4) + '<h2>热播榜</h2><div class="swiper">'
                + card(9) + card(4) + '</div>')
        self.client._http.request.return_value = page.encode()
        result = self.client.home()
        self.client._api_get.assert_not_called()
        self.assertEqual(result['source'], 'site')
        self.assertEqual(result['tags'], ['城市'])
        self.assertEqual([x['id'] for x in result['featured']], [4])
        first, second = result['sections']
        self.assertEqual([first['title'], second['title']], ['最新更新', '热播榜'])
        self.assertEqual([v['id'] for v in first['items']], [4, 9])
        self.assertEqual([v['id'] for v in second['items']], [9, 4])
        item = first['items'][0]
        self.assertEqual(item['title'], '剧集 4')
        self.assertEqual(item['tags'], ['旅行'])
        self.assertEqual(item['cover'], BASE + '/covers/4.jpg')
        self.assertEqual(item['score'], 9.2)
        self.assertEqual(item['ep_count'], 12)
        self.assertEqual(item['episode_label'], '更新至第 12 集')

    def test_cached_home_scoped_to_client_and_manual_refresh(self):
        settings = Mock(data={"base": BASE})
        settings.proxy_urls.return_value = []
        client = SiteClient(settings)
        client._http.request = Mock(side_effect=[card(1).encode(), card(2).encode()])
        client.detect_base()
        first = client.cached_home()
        self.assertIs(client.cached_home(), first)
        client._http.request.assert_called_once()
        self.assertEqual(client.cached_home(refresh=True)['sections'][0]['items'][0]['id'], 2)
        self.assertEqual(client._http.request.call_count, 2)

    def test_hidden_templates_and_unrelated_content_are_excluded(self):
        data = parse_home('<template>' + card(2) + '</template><section hidden>' + card(3)
                          + '</section><h2>专题</h2><a class="hg-topic-card" href="/topics/sky/">'
                          '<h2>晴天</h2>共 7 部剧集</a><h2>图文</h2>'
                          '<a class="hg-post-card" href="/archives/55/" title="随笔"></a>'
                          '<script>someScript()</script><footer>' + card(7) + '</footer>', BASE)
        topic, posts = data['sections']
        self.assertEqual(topic['items'][0]['slug'], 'sky')
        self.assertEqual(topic['items'][0]['count'], 7)
        self.assertEqual(posts['items'][0]['id'], 55)
        self.assertEqual(posts['kind'], 'image')

    def test_empty_home_uses_latest_not_rank_and_never_resorts_by_heat(self):
        self.client._http.request.return_value = b'<main></main>'
        self.client._api_get.return_value = {'items':[
            {'id':n, 'title':str(n), 'hot':100-n} for n in (5, 9, 8, 7, 6, 3, 1)]}
        result = self.client.home()
        self.assertEqual(result['source'], 'catalog')
        self.assertEqual([x['id'] for x in result['featured']], [5, 9, 8, 7, 6, 3])
        self.assertEqual([x['id'] for x in result['sections'][0]['items']], [5, 9, 8, 7, 6, 3, 1])
        self.client._api_get.assert_called_once_with('/api/videos', {'page': 1, 'sort': 'new'})

    def test_auto_browsing_uses_official_order_without_switching_media(self):
        self.client.settings.data["base"] = ""
        official = Mock()
        self.client._new_http = Mock(return_value=official)
        official.request.return_value = card(8).encode()
        self.client._http.request.return_value = card(3).encode()
        self.assertEqual(self.client.home()['site'], DEFAULT_BASE)
        self.assertEqual(self.client.catalog_page('newest')[0][0]['id'], 8)
        self.client._http.request.assert_not_called()
        self.assertEqual(self.client.base, BASE)
        official.request.side_effect = HGCoreError('offline')
        self.assertEqual(self.client.home()['site'], BASE)
        attempts = official.request.call_count
        self.assertEqual(self.client.catalog_page('newest')[0][0]['id'], 3)
        self.assertEqual(official.request.call_count, attempts)
        self.client.settings.data['base'] = BASE
        official.reset_mock()
        self.assertEqual(self.client.home()['site'], BASE)
        official.request.assert_not_called()

    def test_carousel_uses_each_device_order_and_ignores_ads_and_executable_scripts(self):
        def slide(i):
            return dict(videoId=i, title='标题 ' + str(i), cover='/wide.jpg', thumb='/small.jpg',
                        mobileCover='/mobile.jpg', mobileSubtitle='旅行 · 全8集', tags=['旅行'],
                        desc='剧情介绍', episode='全8集', score='9.6')

        def script(attr, records):
            return f'<script type="application/json" {attr}="">{json.dumps(records)}</script>'

        desktop = [slide(9), dict(slide(10), isAd=True), slide(9), slide(7), None, {'videoId':'x'}]
        mobile = [slide(7), slide(9), dict(slide(5), cover='javascript:bad()', thumb='data:x')]
        src = ('<section class="hg-hero"><a href="/video/1/"></a>' +
               script("data-hero-slides", desktop) + script("data-hero-mobile-slides", mobile) +
               '<script>window.location="/video/2/"</script></section>' + card(5))
        data = parse_home(src, BASE)
        self.assertEqual([it['id'] for it in data['featured']], [9, 7])
        self.assertEqual([it['id'] for it in data['mobile_featured']], [7, 9, 5])
        item = data['featured'][0]
        self.assertEqual([item[k] for k in ('banner', 'cover', 'mobile_banner')],
                         [BASE + '/' + s + '.jpg' for s in ('wide','small','mobile')])
        self.assertEqual((item['score'], item['ep_count'], item['subtitle']), (9.6, 8, '旅行 · 全8集'))
        self.assertEqual(data['mobile_featured'][2]['cover'], BASE + '/mobile.jpg')
        invalid = '<script type="application/json" data-hero-slides>[broken]</script>'
        self.assertEqual(parse_home(invalid + card(5), BASE)['sections'][0]['items'][0]['id'], 5)

    def test_suggestions_notices_and_mobile_card_flags(self):
        src = ('<header><div class="hg-search-suggest" hidden>'
               '<div class="hg-search-suggest__hot-item"><a href="/video/41/">热门</a>'
               '<span class="hg-search-suggest__heat">3.1w</span></div>' + card(4) + '</div></header>'
               '<span class="hg-announce__text">第一条 &amp; 第二条</span>'
               '<a class="hg-announce__link" href="javascript:void(0)">详情</a>'
               '<span class="hg-announce__text">第三条</span>'
               '<a href="/tag/sky/">天空</a><h2>最近上新</h2>'
               '<div class="hg-drama-card hg-home-featured-desktop-only">'
               '<a href="/video/7/"><img data-src="/art.jpg" alt="星空"></a>'
               '<span class="hg-drama-card__badge">原创</span>'
               '<span class="hg-drama-card__badge hg-drama-card__badge--hot">热播</span>'
               '<span class="hg-drama-card__views"><img src="/icon.svg">18.5w</span>'
               '<span class="hg-tag">旅行</span></div>')
        data = parse_home(src, BASE)
        self.assertEqual(data['suggestions']['hot'][0]['heat_label'], '3.1w')
        self.assertEqual(data['suggestions']['guess'][0]['id'], 4)
        self.assertEqual(data['notices'], [{'text':'第一条 & 第二条'}, {'text':'第三条'}])
        self.assertEqual(data['tag_slugs'], {'天空': 'sky'})
        self.assertEqual(len(data['sections']), 1)
        item, = data['sections'][0]['items']
        self.assertEqual((item['visibility'],item['heat_label'],item['tags']), ('desktop','18.5w',['旅行']))
        self.assertTrue(item['is_original'] and item['is_hot'])
        self.assertFalse(item['is_new'])

    def test_channel_template_and_active_panel_have_separate_pages(self):
        body = ('<main><div class="hg-card-grid" data-channel-panel="latest" hidden></div>'
                '<template data-panel-cards="latest">' + card(4) + '</template>'
                '<span data-hg-pager-jump data-pages="7"></span>'
                '<div class="hg-card-grid is-active" data-channel-panel="hot">' + card(9) + '</div>'
                '<span data-hg-pager-jump data-pages="14"></span></main>')
        for panel, key, total in [('latest',4,7), ('hot',9,14)]:
            items, pg = parse_catalog(body, BASE, panel=panel)
            self.assertEqual([i['id'] for i in items], [key])
            self.assertEqual(pg['pages'], total)

    def test_catalog_urls_are_built_from_known_routes_only(self):
        self.client._http.request.return_value = card(1).encode()
        for key, opts, expected in [
            ('duanju', {'view':'hot', 'page':2}, '/ai-duanju/hot/2/'),
            ('original', {'view':'manju'}, '/original/manju/'),
            ('tag', {'slug':'sky', 'page':2}, '/tag/sky/page/2/'),
            ('search', {'keyword':'a/b&c'}, '/search/video/a%2Fb%26c/'),
        ]:
            self.client.catalog_page(key, **opts)
            self.assertEqual(self.client._http.request.call_args.args, ('GET',expected))
        self.client._http.request.reset_mock()
        for key in ('topic', 'tag', 'unknown'):
            with self.assertRaises(HGCoreError):
                self.client.catalog_page(key, slug='../settings')
        self.client._http.request.assert_not_called()

    def test_unavailable_lists_fall_back_to_recent_and_exclude_articles(self):
        self.client._http.request.side_effect = HGCoreError('offline')
        self.client._api_get.side_effect = HGCoreError('offline')
        self.client.module_page = Mock(side_effect=[
            ([{'id':30, 'created_at':'2026-07-01'}], {}),
            ([{'id':1, 'created_at':'2026-08-01'}], {}), ([], {})])
        feed = self.client.home()
        self.assertEqual([i['id'] for i in feed['featured']], [1, 30])
        self.assertTrue(all(c.kwargs['sort']=='new' for c in self.client.module_page.call_args_list))
        self.client.recent = Mock(return_value=[])
        with self.assertRaises(HGCoreError):
            self.client.home()
