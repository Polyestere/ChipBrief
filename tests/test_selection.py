from datetime import date
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from news_report.article_messages import ArticleMessage, MessageFilter, conflicts
from news_report.cache import NewsCache
from news_report.content_similarity import same_event
from news_report.figures import exchange_match, numeric_facts, review_unmatched_figures
from news_report.models import Article, CATEGORIES, Job, Settings
from news_report.news import Cancelled, DuplicateFilter, NewsCollector, parse_feed, relevant, similar
from news_report.relevance import TopicMatcher
from news_report.sections import read_section
from news_report.service import CandidateBatch, ReportService, open_job

DAY = date(2026, 12, 13)


def article(index, category='반도체 시장'):
    return Article(f'검증용 기사 {index}', f'https://example.com/{index}', category, DAY.isoformat(),
                   body=f'검증용 반도체 원문 {index}.' * 30)


class FigureTests(unittest.TestCase):
    def test_amount_and_percentage_units(self):
        for text in ('1조 4000억 달러', '1.4조달러', '1,400,000,000,000달러'):
            self.assertEqual(numeric_facts(text), {'1400000000000:달러'})
        self.assertEqual(numeric_facts('1조 2천억 원'), {'1200000000000:원'})
        self.assertEqual(numeric_facts('3천500억원'), {'350000000000:원'})
        self.assertEqual(numeric_facts('5%p, 5%, 5퍼센트포인트'), {'5:%p', '5:%'})
        self.assertFalse(numeric_facts('1조 4000천억 달러'))

    def test_context_and_reversal(self):
        item = article(1)
        item.body = '내년 전체 수출 1조 4000억 달러, 반도체 수출 7000억 달러.'
        for text in ('내년 전체 수출 4000억 달러', '반도체 수출 1.4조 달러',
                     '내년 전체 수출 7000억 달러', '올해 전체 수출 1.4조 달러'):
            item.summary = text
            self.assertTrue(review_unmatched_figures(item), text)
        item.summary = '내년 전체 수출 1.4조 달러'
        self.assertFalse(review_unmatched_figures(item))
        item.body = '5%에서 8%로 상승'
        item.summary = '8%에서 5%로 하락'
        self.assertIn('변화 방향', review_unmatched_figures(item))

    def test_conversion_is_corroboration_only_with_metadata(self):
        left = '내년 반도체 수출 1조4000억 달러'
        right = '내년 반도체 수출 약 1900조 원'
        self.assertFalse(exchange_match(left, right))
        left += ' (달러당 1,350원 적용)'
        self.assertTrue(exchange_match(left, right))
        for text in ('올해 반도체 수출 약 1900조 원', '내년 전체 수출 약 1900조 원',
                     '내년 반도체 수출 1900조 원', '내년 반도체 수출 약 2100조 원'):
            self.assertFalse(exchange_match(left, text))

    def test_missing_date_and_transaction_direction(self):
        item = article(1)
        item.body = '루미이 누리에 도금장비를 공급한다. 계약 기간은 지난 10일부터 2028년 1월 26일까지다.'
        item.summary = '루미은 누리으로부터 장비를 공급했다. 2024년 10월 1일부터 계약이 시작됐다.'
        reason = review_unmatched_figures(item)
        for label in ('공급자', '2024년', '10월 1일'):
            self.assertIn(label, reason)

    def test_preserve_rounded_percentage_precision(self):
        item = article(2)
        item.body = '시가총액 비중은 44.5961%다.'
        item.summary = '비중은 44.6%다.'
        self.assertFalse(review_unmatched_figures(item))
        item.summary = '비중은 44.5%다.'
        self.assertTrue(review_unmatched_figures(item))


class CandidateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.settings = Settings(output_dir=folder.name, summary_mode='extract')
        self.batch = CandidateBatch(DAY, tuple(article(i, CATEGORIES[i % 3]) for i in range(10)))

    def test_message_conflicts(self):
        first = ArticleMessage('올해 반도체 수출이 증가했다', '반도체 수출', '증가', '', 'increase', 'result')
        second = ArticleMessage('내년 반도체 수출이 증가할 전망이다', '반도체 수출', '증가', '', 'increase', 'forecast')
        self.assertTrue(conflicts(first, second))
        self.assertTrue(conflicts(first, ArticleMessage('감소', '수출', '감소', '', 'decrease')))
        left, right = article(1), article(2)
        left.title = '반도체 수출 증가 전망'
        right.title = '반도체 수출 감소 전망'
        self.assertFalse(similar(left, right))
        left.title = '삼성전자 HBM 생산 시설에 대규모 투자 확대'
        right.title = 'SK하이닉스 HBM 생산 시설에 대규모 투자 확대'
        self.assertFalse(similar(left, right))

    def test_search_shows_missing_model_and_asks_for_no_summary(self):
        with patch('news_report.service.execution_date', return_value=DAY), \
             patch('news_report.service.NewsCollector.candidates', side_effect=[[], [], [article(1)]]), \
             patch('news_report.article_messages.LocalAI.validate', side_effect=RuntimeError('모델 미설치')), \
             patch('news_report.service.Summarizer') as summary:
            batch = ReportService().search_candidates(self.settings)
        summary.assert_not_called()
        self.assertEqual(batch.selection_size, 1)
        self.assertIn('모델 미설치', batch.warnings[0])

    def test_higher_quality_wins_and_existing_excluded(self):
        low, high = article(0), article(1)
        high.source = '매체'
        high.author = '기자'
        message = ArticleMessage('수출 증가', '수출', '증가', '', 'increase')
        messages = MessageFilter(self.settings, None, lambda _: None)
        with patch.object(messages.client, 'validate'), patch.object(messages, '_extract', return_value=[message]*2), \
             patch('news_report.article_messages.load_local_model') as load:
            load.return_value.score.return_value = .94
            for pair in ([low, high], [high, low]):
                kept = messages.filter(pair)
                self.assertEqual([x.url for x in kept], [high.url])
            self.assertEqual(messages.filter([high], [low]), [])
            self.assertFalse(low.takeaway)

    def test_cache_expiry(self):
        cache = NewsCache(self.folder, self.fail)
        cache.put('one', {'key': 5}, 5)
        self.assertEqual(cache.get('one'), {'key': 5})
        cache.put('one', {'key': 5}, -1)
        self.assertIsNone(cache.get('one'))

    def test_publisher_date_and_cache(self):
        rss = b'<rss><channel><item><title>HBM</title><link>https://example.com/a</link><pubDate>2026-12-13 11:09:41</pubDate></item></channel></rss>'
        result = parse_feed(rss, '반도체 시장', DAY, DAY)
        self.assertEqual(result[0].published, DAY.isoformat())
        collector = NewsCollector(self.folder)
        with patch.object(collector, 'fetch', side_effect=lambda a: a) as fetch:
            collector._cached_fetch(result[0])
            result[0].category = '장비 제조사'
            self.assertEqual(collector._cached_fetch(result[0]).category, '장비 제조사')
            fetch.assert_called_once()

    def test_rss_skips_invalid_link_and_preserves_article_order(self):
        rss = b'''<rss><channel>
        <item><title>First</title><link>https://example.com/a</link>
        <pubDate>2026-12-13 11:09:41</pubDate></item>
        <item><title>Broken</title><link>https://[broken</link>
        <pubDate>2026-12-13 11:09:41</pubDate></item>
        <item><title>Last</title><link>https://example.com/b</link>
        <pubDate>2026-12-13 11:09:41</pubDate></item>
        </channel></rss>'''
        items = parse_feed(rss, 'HBM', DAY, DAY)
        self.assertEqual([(item.title, item.url) for item in items],
                         [('First', 'https://example.com/a'), ('Last', 'https://example.com/b')])

    def test_invalid_selection_never_summarized(self):
        for indices in (
            [], [0, 0], [0] * 8, list(range(9)), list(range(7)) + [-1],
            [True], ['0'], [len(self.batch.articles)],
        ):
            with self.subTest(indices=indices), patch('news_report.service.Summarizer') as summary:
                with self.assertRaises(ValueError):
                    ReportService().generate_selected(self.settings, self.batch, indices)
                summary.assert_not_called()

    def test_partial_selection_only_queues_checked_articles(self):
        service = ReportService()
        with patch.object(service, 'resume') as resume:
            for size in range(1, 9):
                with self.subTest(size=size):
                    service.generate_selected(self.settings, self.batch, list(range(size)))
                    job = resume.call_args.args[0]
                    self.assertEqual(job.pending, list(range(size)))
                    self.assertEqual(job.slots[size:], [None] * (8 - size))
                    self.assertEqual({a.url for a in job.slots if a},
                                     {a.url for a in self.batch.articles[:size]})

    def test_section_dates_and_publisher_links(self):
        data = '''<ul>
        <li class="altlist-webzine-item"><h2><a href="/news/x">연말 결산</a></h2>
        <p>장비 수주</p><div class="altlist-info-item">12-31 16:00</div></li>
        <li class="altlist-webzine-item"><h2><a href="https://other.org/x">외부</a></h2>
        <div class="altlist-info-item">01-01 16:00</div></li>
        <li class="altlist-webzine-item"><h2><a href="/y">지난 기사</a></h2>
        <div class="altlist-info-item">12-28 16:00</div></li></ul>'''.encode()
        items = read_section('디일렉 반도체', date(2025, 12, 30), date(2026, 1, 1), lambda _: data, lambda: None)
        self.assertEqual([(a.url, a.published, a.body) for a in items],
                         [('https://www.thelec.kr/news/x', '2025-12-31', '장비 수주')])

    def test_rss_preview_is_not_used_as_article_body(self):
        data = '''<rss><channel><item><title>최초 공개</title><link>https://example.com/a</link>
        <description><![CDATA[<p>반도체 웨이퍼 장비 개발</p>]]></description>
        <pubDate>Sat, 12 Dec 2026 16:15:00 GMT</pubDate></item></channel></rss>'''.encode()
        items = parse_feed(data, '장비 제조사', DAY, DAY, snippets=True)
        self.assertEqual(items[0].body, '반도체 웨이퍼 장비 개발')
        collector = NewsCollector(self.folder, duplicate=DuplicateFilter(False, self.fail))
        def fetch(item):
            item.body = '통신장비 공급. 휴대폰 상품 소개.'
            return item
        with patch.object(collector, '_feeds', return_value=[items]), patch.object(collector, 'fetch', side_effect=fetch) as call:
            self.assertEqual(collector.candidates('장비 제조사', DAY, DAY, [], spread=True), [])
            call.assert_called_once()

    def test_semantic_rescue_and_continuation_without_repeat(self):
        items = [article(i) for i in range(4)]
        for item in items:
            item.body = ''
        items[-1].url = items[0].url
        collector = NewsCollector(self.folder)
        def fetch(item):
            item.body = '반도체 수출 시장 성장세가 이어지고 있다.'
            if item.url.endswith('/0'):
                item.published = '2026-12-08'
            return item
        with patch.object(collector, '_feeds', return_value=[items]) as feeds, \
             patch.object(collector.matcher, 'score', return_value=[(.6, 0), (.5, 0), (.1, 0)]), \
             patch.object(collector, 'fetch', side_effect=fetch) as call:
            self.assertEqual(collector.candidates('반도체 시장', DAY, DAY, [], 1, spread=True), [])
            self.assertTrue(collector.has_more('반도체 시장'))
            self.assertEqual(collector.candidates('반도체 시장', DAY, DAY, [], 1, spread=True), [items[1]])
            self.assertFalse(collector.has_more('반도체 시장'))
            feeds.assert_called_once()
            self.assertEqual(call.call_count, 2)

    def test_topic_fallback_and_equipment_focus(self):
        item = article(1, '장비 제조사')
        with patch('news_report.relevance.load_local_model', side_effect=RuntimeError):
            self.assertEqual(TopicMatcher(True, lambda _: None).score([item], lambda: None), [(0., 0.)])
        item.body = '반도체 소재·부품·장비 산업 테스트베드 투자 확대'
        self.assertFalse(relevant(item, expanded=True))
        item.body = '반도체 웨이퍼 식각장비 공급 계약을 체결했다.'
        self.assertTrue(relevant(item, expanded=True))

    def test_equipment_order_rewrites_and_distinct_prices(self):
        first, second = article(0), article(1)
        first.title = '루미, 누리 차세대 기판용 장비 46억원 수주'
        second.title = '누리에 첫 납품 나선 루미…계약액 46억원'
        details = ('루미과 누리은 인쇄회로기판 동도금장비 비아필공정 인공지능 데이터센터 '
                   '생산라인 고다층기판 생산능력 시스템 공정 품질 자동화 납품기간 '
                   '고객사 핵심부품 서버용 메모리 모듈 패키징 소캠 장비의 공급 계약을 체결했다. ')
        first.body = details + '국내 계약 규모는 46억원이다. ' + '도금 방식으로 구리를 채운다. ' * 3
        second.body = '반도체 기판 장비 수주 소식이다. ' + details + '46억 원에 공급하기로 했다. ' + '구매 계획도 밝혔다. ' * 3
        self.assertTrue(same_event(first, second))
        second.title = second.title.replace('46억원', '52억원')
        second.body = second.body.replace('46억', '52억')
        self.assertFalse(same_event(first, second))

    def test_same_study_cited_with_and_without_series_name(self):
        first, second = article(0), article(1)
        first.body = ('한국은행의 ‘BOK 이슈노트 시범 산업단지의 부품 조달 전망과 생산성 분석’ 보고서에서는 '
                      '상장기업의 시가총액과 영업이익이 하드웨어에 편중돼 있다고 분석했다. '
                      '기업 공시 자료로 산업별 거래 관계를 분석하고 각 부문의 규모와 영업 실적을 비교했다. '
                      '연구진은 소프트웨어 부문과 연계한 성장 전략을 제안하고 구체적인 지원 방안도 논의했다.')
        second.body = ("한국은행 세미나에서 발표된 '시범 산업단지의 부품 조달 전망과 생산성 분석'에 따르면 "
                       '하드웨어에 쏠림이 심해 상장기업의 영업이익 및 시가총액 비중도 크다. '
                       '이날 참석자들은 소프트웨어 산업을 육성할 정책과 서비스 기업의 경쟁력을 강화할 '
                       '여러 방법을 논의하고 연구 인력을 양성하기 위한 장기 과제도 따로 정리했다.')
        self.assertTrue(same_event(first, second))

    def test_topic_scores_reused_without_reading_raw_text_from_disk(self):
        storage = NewsCache(self.folder, self.fail)
        match = TopicMatcher(True, self.fail, storage)
        item = article(7)
        key = NewsCache.key((item.title + ' ' + item.body[:85]).strip())
        storage.put(match.cache_key, {key: [.52, .18]}, 60)
        with patch('news_report.relevance.load_local_model') as load:
            self.assertEqual(match.score([item], self.fail), [(.52, .18)])
            load.assert_not_called()

    def test_top_up_only_underfilled_field_and_keep_specialized_url(self):
        service = ReportService(semantic_duplicates=False)
        market = [article(i) for i in range(21)]
        tools = article(0, '장비 제조사')
        with patch.object(service, '_duplicate_filter') as duplicate, \
             patch.object(NewsCollector, 'candidates', side_effect=[[], [], market, [tools]]) as calls, \
             patch.object(NewsCollector, 'has_more', side_effect=[True, False, True, False]):
            duplicate.return_value.enabled = False
            duplicate.return_value.return_value = False
            batch = service.search_candidates(self.settings)
        self.assertEqual([c.args[0] for c in calls.call_args_list], ['장비 제조사', '공정 기술', '반도체 시장', '장비 제조사'])
        self.assertEqual(len(batch.articles), 21)
        self.assertIn(tools, batch.articles)

    def test_replacement_refills_after_removing_current_article(self):
        service = ReportService(semantic_duplicates=False)
        old = article(1)
        new = article(2)
        new.title, new.body = '파운드리 매출', '수출 실적이 올랐다.'
        job = Job(DAY.isoformat(), self.settings, [old] + [None]*7)
        with patch.object(NewsCollector, 'candidates', side_effect=[[old], [new]]) as calls, \
             patch.object(NewsCollector, 'has_more', side_effect=[True, False]):
            self.assertEqual(service.alternatives(job, 0), [new])
        self.assertTrue(all(c.kwargs['spread'] for c in calls.call_args_list))

    def test_resume_after_first_article_preserves_selection(self):
        batch = CandidateBatch(DAY, self.batch.articles[:3])
        service = ReportService()
        with patch('news_report.service.Summarizer.summarize', side_effect=[self.batch.articles[0], Cancelled()]):
            with self.assertRaises(Cancelled):
                service.generate_selected(self.settings, batch, [0, 1, 2])
        path = next((self.folder / '.progress').glob('*.job.json'))
        saved = open_job(path)
        self.assertEqual(saved.pending, [1, 2])
        with patch('news_report.service.Summarizer.summarize', side_effect=lambda a: a) as summary:
            job, sidecar = service.resume(saved, path)
        self.assertEqual(summary.call_count, 2)
        self.assertFalse(open_job(sidecar).pending)
        self.assertFalse(open_job(path).resumable)
        self.assertEqual(sum(a is None for a in job.slots), 5)
        self.assertEqual(job.categories(), list(CATEGORIES) + ['미지정'] * 5)
        self.assertEqual({a.url for a in job.slots if a}, {a.url for a in batch.articles})

    def test_past_allocation_does_not_reserve_slots(self):
        self.settings.allocation = dict(zip(CATEGORIES, (8, 0, 0)))
        batch = CandidateBatch(DAY, (article(1, '장비 제조사'), article(2), article(3)))
        service = ReportService()
        with patch.object(service, 'resume') as resume:
            service.generate_selected(self.settings, batch, [0, 2, 1])
        job = resume.call_args.args[0]
        self.assertEqual([a.url for a in job.slots[:3]], [article(i).url for i in (3, 2, 1)])
        self.assertEqual(job.slots[3:], [None] * 5)
        self.assertEqual(job.pending, [0, 1, 2])
