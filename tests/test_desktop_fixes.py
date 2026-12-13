"""Regression tests for the WPF search path, file-only diagnostics and bylines."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from news_report.article_messages import MessageFilter
from news_report.byline import byline, normalize_byline
from news_report.diagnostics import check_environment
from news_report.models import Article, Settings, Job
from news_report.news import Cancelled
from pptx import Presentation
from news_report.service import ReportService, open_job



def item(source='', author='', body='', title='반도체 장비 개발'):
    return Article(title, 'https://example.org/item', '장비 제조사', '2026-12-13',
                   source=source, author=author, body=body)


class AttributionTests(unittest.TestCase):
    def test_byline_sources(self):
        for source, author, body, expected in [
            ('예시일보', '예시일보', '[예시일보 이하늘 기자] 분석 결과다.', '이하늘 기자'),
            ('샘플경제', '샘플경제; 김가람', '샘플경제 / 김가람 기자 name@example.org', '김가람 기자'),
            ('샘플경제', '샘플경제; 김가람', '', '김가람 기자'),
            ('기술일간', '박별 기자; 기술일간', '[기술일간=박별 기자] 본문', '박별 기자'),
            ('실험뉴스', '전다움 인턴', '기사 소개\n[서울=실험뉴스]전다움 인턴 기자 = 본문', '전다움 인턴 기자'),
            ('매체', '홍길동 기자 입력', '', '홍길동 기자'),
            ('매체', '', '(서울=매체) 유정 기자 = 본문', '유정 기자'),
            ('신문', '', '[신문 박해솔·이하늘 기자] 본문', '박해솔·이하늘 기자'),
            ('신문', '편집국', '사진=이하늘 기자\n김가람 기자는 말했다.', ''),
            ('신문', '', '이하늘 기자가 보도한 내용에 따르면', ''),
            ('신문', '이하늘 기자', '이하늘 기자 | 입력 : 2026\n[김가람 기자] 본문', ''),
            ('예시일보', '예시일보', '본문만 있습니다.', ''),
        ]:
            with self.subTest(author=author, body=body):
                row = item(source, author, body)
                self.assertEqual(byline(row), (source, expected))
                self.assertEqual(byline(normalize_byline(row)), (source, expected))

    def test_byline_only_edit_preserves_review_and_can_be_cleared(self):
        with TemporaryDirectory() as folder:
            settings = Settings(output_dir=folder)
            row = item('예시일보', '예시일보', '[예시일보 이하늘 기자] 기사 본문')
            row.review_required = True
            row.review_reason = '검토 필요'
            job = Job('2026-12-13', settings, [row] + [None]*7)
            service = ReportService()
            first, path = service.publish(job)
            self.assertEqual(open_job(path).slots[0].author, '이하늘 기자')
            values = dict(key_point='', summary='', implication='')
            for value in ['홍길동 기자', '']:
                saved, corrected = service.update_article(first, 0, values, author=value)
                self.assertEqual(open_job(corrected).slots[0].author, value)
                self.assertTrue(saved.slots[0].review_required)
                view = Presentation(saved.report_path).slides[2]
                expected = '예시일보' + (', ' + value if value else '')
                self.assertEqual(next(shape.text for shape in view.shapes if shape.name == 'byline'), expected)
            self.assertEqual(open_job(path).slots[0].author, '이하늘 기자')


class SearchTests(unittest.TestCase):
    def test_quick_messages_do_not_generate_or_pollute_deep_cache(self):
        with TemporaryDirectory() as folder:
            s = Settings(output_dir=folder)
            sentence = '국내 반도체 장비 업체가 웨이퍼 세정 장비의 개발을 마쳤다.'
            first = item(body='[매체 이하늘 기자] ' + sentence)
            other = item(body=sentence, title='반도체 장비 개발 완료')
            other.url += '2'
            quick = MessageFilter(s, None, lambda _: None, quick=True)
            with patch.object(quick.client, 'validate') as validate, patch.object(quick.client, 'generate') as generate, \
                    patch('news_report.article_messages.load_local_model') as model:
                model.return_value.score.return_value = .95
                result = quick.filter([first, other])
                self.assertEqual([a.takeaway for a in result], [sentence])
                self.assertEqual(len(quick.excluded), 1)
                validate.assert_not_called()
                generate.assert_not_called()
                self.assertEqual(quick.filter([first], [other]), [])
            self.assertEqual(quick.warning, '')
            with patch.object(quick.cache, 'put') as store, patch('news_report.article_messages.load_local_model'):
                quick.filter([first])
                store.assert_not_called()

    def test_quick_diagnostics_no_inference_or_server_start(self):
        with TemporaryDirectory() as folder, patch('news_report.diagnostics.LocalAI.validate') as validate, \
                patch('news_report.local_embeddings.LocalEmbeddings') as load:
            stop = Event()
            msg = check_environment(Settings(output_dir=folder), stop, lambda _: None)
            self.assertIn('문장 의미 비교 모델', msg)
            validate.assert_called_once_with(timeout=1, start_backend=False)
            load.assert_not_called()
            stop.set()
            with self.assertRaises(Cancelled):
                check_environment(Settings(output_dir=folder), stop, lambda _: None)
