from copy import deepcopy
import tempfile
import unittest
from unittest.mock import patch

from news_report.models import Article, Job, Settings
from news_report.news import article_url_key, exclude_duplicates, similar
from news_report.service import ReportService


def article(title, url, body='', category='반도체 시장'):
    return Article(title, url, category, '2026-12-06', body=body)


BODY = '''검증용 기업은 신규 웨이퍼 세정 설비의 시험 운전을 시작했다. 장비는 공정에서 발생하는
미세 입자를 제거하고 제품 표면의 오염도를 낮추기 위해 개발됐다. 연구진은 서로 다른 조건에서
세정액의 흐름과 노즐 압력을 조절하고 실험 결과를 비교했다. 시험은 입자 제거율과 처리 속도를
동시에 측정하는 방식으로 진행됐다. 생산 부서는 유지보수 시간과 소모품 사용량을 별도로 기록했다.
이번 검증에서는 공정 간 간섭을 줄이기 위한 배관 설계도 함께 확인했다. 회사는 외부 평가 기관의
분석 결과를 받은 뒤 추가 실험 여부를 결정할 예정이다. 공개된 자료에는 고객사 이름이나 확정된
납품 일정은 포함되지 않았다. 이 문단은 실제 뉴스가 아닌 중복 판별 검증용 데이터이다.'''


class DuplicateTests(unittest.TestCase):
    def test_url_variants_tracking_order_mobile_and_protocol_match(self):
        first = article('첫 번째 표시 제목', 'https://www.example.com/news?id=42&section=chip&utm_source=feed')
        second = article('완전히 다른 표시 제목', 'http://m.example.com/news?section=chip&id=42#photo')
        self.assertTrue(similar(first, second))
        self.assertEqual(article_url_key(first.url), article_url_key(second.url))
        self.assertEqual(article_url_key('https://example.com/news?id=42&amp;section=chip'), article_url_key(second.url))
        self.assertNotEqual(article_url_key(first.url), article_url_key('https://example.com/news?id=43&section=chip'))

    def test_microsoft_click_id_is_ignored_for_duplicate_urls(self):
        original = article('', 'https://example.com/news?id=42')
        for parameter in ('msclkid', 'MSCLKID', 'MsClKiD'):
            with self.subTest(parameter=parameter):
                tracked = article('', f'https://example.com/news?id=42&{parameter}=tracking')
                different = article('', f'https://example.com/news?id=43&{parameter}=tracking')
                self.assertTrue(similar(original, tracked))
                self.assertFalse(similar(original, different))

    def test_headline_html_quotes_whitespace_and_width_are_normalized(self):
        first = article('삼성전자 “HBM 신규 투자 확대”', 'https://example.com/one')
        second = article('삼성전자 &quot;ＨＢＭ 신규투자 확대&quot;', 'https://another.example/two')
        self.assertTrue(similar(first, second))

    def test_syndicated_body_with_changed_title_is_detected(self):
        first = article('신규 세정 장비 시험 운전 소식', 'https://example.com/one', BODY)
        second = article('공정 오염도 평가 결과 공개', 'https://another.example/two',
                         BODY.replace('시험 운전', '시범 운전').replace('별도로 기록했다', '따로 기록했다'))
        self.assertTrue(similar(first, second))

    def test_missing_urls_and_titles_do_not_make_unrelated_items_duplicates(self):
        self.assertFalse(similar(article('', ''), article('', '')))
        first = article('검증용 업체 10조원 투자 발표', 'https://example.com/one')
        second = article('검증용 업체 20조원 투자 발표', 'https://example.com/two')
        self.assertFalse(similar(first, second))

    def test_similar_topic_does_not_remove_a_different_article(self):
        first = article('반도체 세정 장비 신규 실험 결과 발표', 'https://example.com/one', BODY)
        second = article('국내 메모리 수출 시장 가격 전망', 'https://example.com/two',
                         '검증용 시장 자료에서는 수출액과 판매 가격을 집계했다. 소비재 수요는 지역마다 차이가 났다. '
                         '분석가는 고객 주문과 재고 수준을 기준으로 매출 전망을 조정했다. ' * 5)
        self.assertFalse(similar(first, second))

    def test_list_excludes_every_existing_slot_and_repeated_candidates(self):
        current = article('현재 선택한 기사', 'https://example.com/current', category='공정 기술')
        other = article('다른 슬라이드에 이미 있는 기사', 'https://example.com/other')
        first = article('새 장비 도입 계약 소식', 'https://example.com/new1', category='장비 제조사')
        second = article('해외 수출 실적 집계 발표', 'https://example.com/new2')
        duplicate = deepcopy(first)
        duplicate.url += '?utm_medium=test'
        candidates = [deepcopy(current), first, deepcopy(other), duplicate, second]
        self.assertEqual(exclude_duplicates(candidates, [current, other]), [first, second])
        self.assertEqual(len(candidates), 5)

    def test_service_filters_again_after_collector_returns_candidates(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(output_dir=folder)
            current = article('현재 선택한 기사', 'https://example.com/current', category='공정 기술')
            other = article('다른 슬라이드 기사', 'https://example.com/other')
            unique = article('완전히 새로운 장비 계약 소식', 'https://example.com/new', category='장비 제조사')
            job = Job('2026-12-06', settings, [current, other] + [None]*6)
            before = deepcopy(job)
            logs = []
            with patch('news_report.service.NewsCollector.candidates', return_value=[current, unique, other, deepcopy(unique)]), \
                    patch('news_report.article_messages.LocalAI.validate', side_effect=RuntimeError('offline')):
                result = ReportService(log=logs.append).alternatives(job, 0, '장비 제조사')
            self.assertEqual(result, [unique])
            self.assertEqual(job, before)
            self.assertTrue(any('중복 3개 제외' in line for line in logs))

    def test_duplicate_is_rejected_before_any_summary_request(self):
        current = article('현재 선택한 기사', 'https://example.com/current', category='공정 기술')
        duplicate = article('다른 분야로 표시된 동일 기사', 'http://www.example.com/current?utm_source=feed', category='장비 제조사')
        job = Job('2026-12-06', Settings(), [current] + [None]*7)
        with patch('news_report.service.Summarizer') as summarizer:
            with self.assertRaisesRegex(ValueError, '이미 포함'):
                ReportService().replace_article(job, 0, duplicate)
        summarizer.assert_not_called()

    def test_malformed_url_does_not_break_duplicate_filter(self):
        for url in ('https://example.com:invalid/news', 'https://[broken/', 'not-a-url'):
            with self.subTest(url=url):
                self.assertEqual(article_url_key(url), '')


if __name__ == '__main__':
    unittest.main()
